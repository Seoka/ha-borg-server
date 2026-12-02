# SPDX-License-Identifier: GPL-3.0-or-later
"""Konstanten der Integration Borg Server."""

from collections.abc import Callable

from homeassistant.util.hass_dict import HassKey

DOMAIN = "borg_server"

CONF_TOKEN = "token"

DATA_BACKUP_AGENT_LISTENERS: HassKey[list[Callable[[], None]]] = HassKey(
    f"{DOMAIN}.backup_agent_listeners"
)
