"""The client side of the network operator."""

import os

# Must be there before the A2A SDK is imported. Its own tracing is deprecated and warns.
os.environ["OTEL_INSTRUMENTATION_A2A_SDK_ENABLED"] = "false"
