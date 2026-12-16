import ctypes
import json
import os
from pathlib import Path

# Windows API constants
CDS_UPDATEREGISTRY = 0x01
DISP_CHANGE_SUCCESSFUL = 0

class DISPLAY_DEVICE(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("DeviceName", ctypes.c_wchar * 32),
        ("DeviceString", ctypes.c_wchar * 128),
        ("StateFlags", ctypes.c_ulong),
        ("DeviceID", ctypes.c_wchar * 128),
        ("DeviceKey", ctypes.c_wchar * 128)
    ]

class DEVMODE(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", ctypes.c_wchar * 32),
        ("dmSpecVersion", ctypes.c_ushort),
        ("dmDriverVersion", ctypes.c_ushort),
        ("dmSize", ctypes.c_ushort),
        ("dmDriverExtra", ctypes.c_ushort),
        ("dmFields", ctypes.c_ulong),
        ("dmPositionX", ctypes.c_long),
        ("dmPositionY", ctypes.c_long),
        ("dmDisplayOrientation", ctypes.c_ulong),
        ("dmDisplayFixedOutput", ctypes.c_ulong),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", ctypes.c_wchar * 32),
        ("dmLogPixels", ctypes.c_ushort),
        ("dmBitsPerPel", ctypes.c_ulong),
        ("dmPelsWidth", ctypes.c_ulong),
        ("dmPelsHeight", ctypes.c_ulong),
        ("dmDisplayFlags", ctypes.c_ulong),
        ("dmDisplayFrequency", ctypes.c_ulong),
        ("dmICMMethod", ctypes.c_ulong),
        ("dmICMIntent", ctypes.c_ulong),
        ("dmMediaType", ctypes.c_ulong),
        ("dmDitherType", ctypes.c_ulong),
        ("dmReserved1", ctypes.c_ulong),
        ("dmReserved2", ctypes.c_ulong),
        ("dmPanningWidth", ctypes.c_ulong),
        ("dmPanningHeight", ctypes.c_ulong)
    ]

class DisplayManager:
    def __init__(self, config_dir: Path):
        self.config_file = config_dir / ".display_backup.json"
        self.user32 = ctypes.windll.user32

    def current_size(self):
        """(width, height) right now, or None."""
        cur = self._get_current_settings()
        return (cur["width"], cur["height"]) if cur else None

    def has_backup(self) -> bool:
        return self.config_file.exists()

    def _get_current_settings(self):
        devmode = DEVMODE()
        devmode.dmSize = ctypes.sizeof(DEVMODE)
        # ENUM_CURRENT_SETTINGS = -1
        if self.user32.EnumDisplaySettingsW(None, -1, ctypes.byref(devmode)):
            return {
                "width": devmode.dmPelsWidth,
                "height": devmode.dmPelsHeight,
                "frequency": devmode.dmDisplayFrequency
            }
        return None

    def _change_settings(self, width, height, frequency=60):
        devmode = DEVMODE()
        devmode.dmSize = ctypes.sizeof(DEVMODE)
        devmode.dmPelsWidth = width
        devmode.dmPelsHeight = height
        devmode.dmDisplayFrequency = frequency
        # DM_PELSWIDTH | DM_PELSHEIGHT | DM_DISPLAYFREQUENCY
        devmode.dmFields = 0x80000 | 0x100000 | 0x400000
        
        result = self.user32.ChangeDisplaySettingsW(ctypes.byref(devmode), CDS_UPDATEREGISTRY)
        return result == DISP_CHANGE_SUCCESSFUL

    def save_original_and_force_1080p(self):
        """Saves current settings and switches to 1920x1080."""
        current = self._get_current_settings()
        if not current:
            return False, "Could not read current display settings."

        # Save the ORIGINAL settings to a file in case of a hard crash. If a backup already exists (the app crashed
        # while the display was forced), it holds the real original, so keep it instead of overwriting it with 1920x1080.
        if not self.config_file.exists():
            with open(self.config_file, "w") as f:
                json.dump(current, f)

        # Only change if not already 1080p (avoid unnecessary flicker)
        if current["width"] == 1920 and current["height"] == 1080:
            return True, "Already at 1920x1080."

        success = self._change_settings(1920, 1080)
        if success:
            return True, "Forced display to 1920x1080."
        else:
            return False, "Failed to change resolution. (Maybe a fullscreen game is locking it?)"

    def restore_original(self):
        """Restores settings from the backup file and deletes it."""
        if not self.config_file.exists():
            return True, "No backup file found."

        try:
            with open(self.config_file, "r") as f:
                original = json.load(f)
            
            success = self._change_settings(
                original["width"], 
                original["height"], 
                original.get("frequency", 60)
            )
            
            if success:
                self.config_file.unlink() # Delete backup on success
                return True, "Restored original display settings."
            else:
                return False, "Failed to restore original display settings."
        except Exception as e:
            return False, f"Error restoring settings: {e}"