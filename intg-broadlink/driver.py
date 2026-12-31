#!/usr/bin/env python3
"""
This module implements a Remote Two/3 integration driver for Broadlink devices.

:copyright: (c) 2025 Jack Powell.
:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio

from ucapi_framework import BaseIntegrationDriver, get_config_path

from config_manager import BroadlinkConfig, BroadlinkConfigManager
from discover import BroadlinkDiscovery
from ir_emitter import BroadlinkIREmitter
from media_player import BroadlinkMediaPlayer
from remote import BroadlinkRemote
from rm import Broadlink
from sensor import create_sensor_entities
from setup import BroadlinkSetupFlow


async def main() -> None:
    """Start the Remote Two integration driver."""
    BaseIntegrationDriver.configure_logging()

    driver = BaseIntegrationDriver[Broadlink, BroadlinkConfig](
        device_class=Broadlink,
        entity_classes=[
            BroadlinkMediaPlayer,
            BroadlinkRemote,
            BroadlinkIREmitter,
            create_sensor_entities,
        ],
        driver_id="broadlink_driver",
        require_connection_before_registry=True,
    )

    try:
        driver.config_manager = BroadlinkConfigManager(
            get_config_path(driver.api.config_dir_path),
            driver.on_device_added,
            driver.on_device_removed,
            config_class=BroadlinkConfig,
        )

        await driver.register_all_device_instances()

        discovery = BroadlinkDiscovery(timeout=1)
        setup_handler = BroadlinkSetupFlow.create_handler(driver, discovery=discovery)
        await driver.api.init("driver.json", setup_handler)

        await driver.run()
    finally:
        await driver.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
