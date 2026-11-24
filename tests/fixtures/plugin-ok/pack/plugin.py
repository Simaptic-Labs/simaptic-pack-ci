from typing import override

from empire.server.core.plugins import BasePlugin

from . import info


class Plugin(BasePlugin):
    description = info.DESCRIPTION

    @override
    def on_load(self, db):
        pass
