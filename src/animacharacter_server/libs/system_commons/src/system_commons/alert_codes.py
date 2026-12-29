"""
Container module for all alert codes. Each alert code is globally unique.

"""

# session manager related
INF_SESSION_CREATION_REQUEST = 100
INF_SESSION_CLOSURE_REQUEST = 110
INF_SESSION_CREATION_OK = 120
INF_SESSION_CLOSURE_OK = 130
ERR_SESSION_CREATION_FAILED = 140
ERR_SESSION_CLOSURE_FAILED = 150


# hw controller related
WRN_HW_CONTROLLER_WARNING = 160
ERR_HW_CONTROLLER_ERROR = 170
FTL_HW_CONTROLLER_FATAL = 180

# process alerts
FTL_CORE_PROC_CRASH = 200
ERR_NONCRITICAL_PROC_CRASH = 230
HEARTBEAT_TIMEOUT = 220 # heartbeat timeout

# modern orchestration alerts (system_alerts IDs)
SUPERVISOR_SHUTDOWN = "supervisor.shutdown"
CORE_BOND_LOST = "bond.core.lost"
NONCORE_BOND_LOST = "bond.noncore.lost"
NODE_LIFECYCLE_FAILED = "lifecycle.node.failed"
CORE_PROCESS_CRASH = "process.core.crash"
HARDWARE_CONTROLLER_FATAL = "hardware.controller.fatal"