# SPDX-License-Identifier: AGPL-3.0-or-later

"""The live stack's RethinkDB connection for the integration suites."""

from isardvdi_common.connections.rethink_credentials import rethink_connect_kwargs
from rethinkdb import r


def db_connect():
    # a stack the suite cannot reach is a failure, never a skip
    return r.connect(**rethink_connect_kwargs())
