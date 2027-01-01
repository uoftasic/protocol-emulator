# SPDX-License-Identifier: Apache-2.0
"""10 Mbit/s Ethernet over RGMII on the chip RTL: TXC, RGMII TX, RGMII RX and MDIO programs at once.

SCENARIO = tx, rx or duplex. The same traffic and checks as test_rmii.py, with nibbles on the wire
and a receive clock of the PHY that is not the chip clock.
"""

import os

os.environ["ETH_IF"] = "rgmii"

from test_rmii import *  # noqa: E402,F401,F403  the test itself
