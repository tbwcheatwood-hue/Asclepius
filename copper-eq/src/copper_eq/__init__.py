"""Copper EQ — a system-wide equalizer for PipeWire.

The GUI lives in :mod:`copper_eq.ui`, the PipeWire/DSP side in
:mod:`copper_eq.dsp`.  Installing the application is done with ``install.sh``
from the repository root.
"""

__all__ = ["APP_DESCRIPTION", "APP_ID", "APP_NAME", "__version__"]

__version__ = "1.0.0"
APP_NAME = "Copper EQ"
APP_ID = "copper-eq"
APP_DESCRIPTION = "System-wide parametric and graphic equalizer for PipeWire"
