"""Desktop computer-use drivers for tstd (TD-3301)."""

from .ax_driver import AccessibilityDriver
from .deskdive import DeskDiveDesktopDriver
from .factory import (
    accessibility_driver_from_config,
    argv_from_command,
    desktop_driver_from_config,
    driver_for_command,
)
from .mcp_driver import LIVE_PLATFORMS, MCP_TOOLS, McpDesktopDriver
from .mock import MockDesktopDriver
from .permissions import ACCESSIBILITY_URL, SCREEN_RECORDING_URL
from .protocol import (
    TINY_PNG,
    DesktopDriver,
    DesktopError,
    is_system_surface,
    scripted_ax_hit_node,
    window_matches,
)

__all__ = [
    "ACCESSIBILITY_URL",
    "LIVE_PLATFORMS",
    "MCP_TOOLS",
    "SCREEN_RECORDING_URL",
    "TINY_PNG",
    "AccessibilityDriver",
    "DeskDiveDesktopDriver",
    "DesktopDriver",
    "DesktopError",
    "McpDesktopDriver",
    "MockDesktopDriver",
    "accessibility_driver_from_config",
    "argv_from_command",
    "desktop_driver_from_config",
    "driver_for_command",
    "is_system_surface",
    "scripted_ax_hit_node",
    "window_matches",
]
