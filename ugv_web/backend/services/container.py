"""Singleton service container initializing hardware bridges once per server process."""
from services.audio_service import AudioService
from services.autonomy_service import AutonomyService
from services.camera_manager import CameraManager
from services.detection_hub import DetectionHub
from services.discovery_beacon import DiscoveryBeacon
from services.estop_service import EStopService
from services.ros_link import RosLink
from services.ros_launcher import RosLauncher
from services.rpi_bridge import RpiBridge
from services.vehicle_sounds import VehicleSounds
from services.voice_drive import VoiceDriver
from services.voice_hub import VoiceHub


class ServiceRegistry:
    def __init__(self) -> None:
        self.rpi = RpiBridge()
        self.cameras = CameraManager(self.rpi)
        self.detections = DetectionHub()
        self.discovery = DiscoveryBeacon()
        self.audio = AudioService()
        # Horn + reverse beep on the robot speaker; the bridge reports every motion command / stop
        self.sounds = VehicleSounds(self.audio)
        self.rpi.add_motion_listener(self.sounds.on_motion)
        self.estop = EStopService(self.rpi, lambda: self.cameras)
        # Sole-owner link: ESP32 feedback -> ROS2, ROS2 cmd_vel -> ESP32 (through the E-Stop / manual-override gate)
        self.ros = RosLink(self.rpi, self.estop)
        self.ros_launcher = RosLauncher()
        # Mapping / 3D / Nav2 gateway to ugv_autonomy_node (cancels navigation on E-Stop)
        self.autonomy = AutonomyService(self.ros, self.estop)
        # Bottom camera: while ROS runs the OAK driver, frames come from ROS instead of direct depthai
        self.cameras.set_ros_oak_source(self.autonomy.ros_owns_oak, self.autonomy.oak_jpeg)
        # Driving by voice (forward / back / turn by angle / faster / slower) with a lidar obstacle check
        self.voice_drive = VoiceDriver(self.rpi, self.estop, self.autonomy)
        # English voice assistant: executes the tools picked by the PC worker (see ugv_ai_worker/VOICE_COMMANDS.md)
        self.voice = VoiceHub(self)


registry = ServiceRegistry()
