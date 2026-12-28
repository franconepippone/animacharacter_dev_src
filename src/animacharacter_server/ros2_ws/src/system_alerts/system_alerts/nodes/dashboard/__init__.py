"""NiceGUI dashboard node and dashboard-only state."""

from .dashboard_node import AlertDashboardNode
from .dashboard_state import ActiveAlert, DashboardState, HistoryEntry

__all__ = [
    'ActiveAlert',
    'AlertDashboardNode',
    'DashboardState',
    'HistoryEntry',
]
