"""Singleton service container initializing hardware bridges once per server process."""
from services.audio_service import AudioService
from services.autonomy_stub import AutonomyFutureService
from services.camera_manager import CameraManager
from services.estop_service import EStopService
from services.rpi_bridge import RpiBridge


class ServiceRegistry:
    def __init__(self) -> None:
        self.rpi = RpiBridge()
        self.cameras = CameraManager(self.rpi)
        self.audio = AudioService()
        self.autonomy = AutonomyFutureService()
        self.estop = EStopService(self.rpi, lambda: self.cameras)


registry = ServiceRegistry()
