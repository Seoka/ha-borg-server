# SPDX-License-Identifier: GPL-3.0-or-later
"""Nur für den Test: spielt die Supervisor-Erkennung der App nach."""

import probatio as vol
from homeassistant.helpers import discovery_flow
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

DOMAIN = "borg_discovery_test"
CONFIG_SCHEMA = vol.Schema({DOMAIN: dict}, extra=vol.ALLOW_EXTRA)


async def async_setup(hass, config):
    cfg = config[DOMAIN]
    discovery_flow.async_create_flow(
        hass,
        "borg_server",
        context={"source": "hassio"},
        data=HassioServiceInfo(
            config={"host": cfg["host"], "port": cfg["port"], "token": cfg["token"], "addon": "Borg Server"},
            name="Borg Server",
            slug="local_borg_server",
            uuid="0123456789abcdef0123456789abcdef",
        ),
    )
    return True
