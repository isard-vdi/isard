#
#   IsardVDI - Open Source KVM Virtual Desktops based on KVM Linux and dockers
#   Copyright (C) 2025 Josep Maria Viñolas Auquer, Miriam Melina Gamboa Valdez
#
#   This program is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or
#   (at your option) any later version.
#
#   This program is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#   GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: AGPL-3.0-or-later

import logging as log
import traceback
from datetime import datetime

import pytz
from cachetools import cached
from isardvdi_common.connections.rethink_connection_factory import (
    RethinkSharedConnection,
)
from isardvdi_common.helpers.alloweds import Alloweds
from isardvdi_common.helpers.error_factory import Error
from isardvdi_common.helpers.safe_format import safe_format
from isardvdi_common.helpers.synchronized_cache import SynchronizedTTLCache
from isardvdi_common.lib.notifications.compute import NotificationsCompute
from isardvdi_common.lib.notifications.notifications_data import (
    NotificationsDataProcessed,
)
from isardvdi_common.lib.notifications.notifications_templates import (
    NotificationTemplatesProcessed,
)
from isardvdi_common.lib.users.users.user import UsersProcessed
from rethinkdb import r

notifications_cache = SynchronizedTTLCache(maxsize=10, ttl=30)


class NotificationsProcessed(RethinkSharedConnection):

    _rdb_table = "notifications"
    computed_functions_mapping = {
        "start_desktop_bastion": NotificationsCompute.start_desktop_bastion,
    }

    @classmethod
    def get_item_notifications_by_trigger(cls, trigger, enabled=True, display=None):
        """
        Returns the notifications for a specific trigger.

        :param trigger: The trigger.
        :type trigger: str
        :param enabled: Filter by enabled notifications.
        :type enabled: bool
        :param display: Filter by display.
        :type display: str or None
        :return: The notifications.
        :rtype: list
        """
        query = r.table(cls._rdb_table).get_all(
            [trigger, enabled], index="trigger_enabled"
        )
        if display:
            query = query.filter(
                lambda notification: notification["display"].contains(display)
            )
        with cls._rdb_context():
            return list(query.order_by(r.desc("order")).run(cls._rdb_connection))

    @classmethod
    def get_user_trigger_notifications_displays(cls, payload, trigger):
        """
        Checks if the user has notifications for the given trigger, returns the displays.

        :param payload: The payload of the request
        :type payload: dict
        :param trigger: The trigger to get the notifications for
        :type trigger: str
        :return: A list of displays if the user has notifications for the given trigger, empty list otherwise
        :rtype: list
        """
        all_notifications = cls.get_item_notifications_by_trigger(trigger)

        # Filter only the allowed notifications
        notifications = []
        for notification in all_notifications:
            if Alloweds.is_allowed(payload, notification, "notifications", True):
                notifications.append(notification)

        user_lang = (
            UsersProcessed.get_user_language(payload["user_id"])
            if any(notification.get("compute") for notification in notifications)
            else None
        )

        displays = []
        # Check if the user has notifications for the trigger
        for notification in notifications:
            # This endpoint gates the login redirect, so one malformed row
            # must never take the whole response down: log it and skip.
            try:
                # Check if the notification must be ignored
                if notification.get(
                    "ignore_after", datetime(1970, 1, 1, tzinfo=pytz.UTC)
                ) != datetime(1970, 1, 1, tzinfo=pytz.UTC) and notification.get(
                    "ignore_after", datetime(1970, 1, 1, tzinfo=pytz.UTC)
                ) < datetime.now().astimezone(
                    pytz.UTC
                ):
                    continue
                if notification["action_id"] == "custom":
                    notifications_data = (
                        NotificationsDataProcessed.get_user_notifications_data(
                            payload["user_id"], "notified", notification["id"]
                        )
                    )
                    if not notifications_data:
                        displays += notification["display"]
                elif notification.get("compute"):
                    # Only the compute function knows whether this user has
                    # anything to be shown, so it decides the display too.
                    func = cls.computed_functions_mapping.get(notification["compute"])
                    if func and func(payload, notification, user_lang):
                        displays += notification["display"]
                else:
                    notifications_data = (
                        NotificationsDataProcessed.get_user_notifications_data(
                            payload["user_id"], "pending", notification["id"], True
                        )
                    )
                    if notifications_data:
                        displays += notification["display"]
            except Exception:
                log.error(
                    f"Notification {notification.get('id')} could not be resolved "
                    f"for trigger '{trigger}' and is skipped: {traceback.format_exc()}"
                )

        return list(set(displays))

    @staticmethod
    def _template_in_user_lang(template_id, user_lang):
        """Template texts in the user language, falling back to the template
        default, its system entry and finally any language it does have."""
        template = NotificationTemplatesProcessed.get_notification_template(template_id)
        default_lang = template["default"]
        lang_entries = template.get("lang") or {}
        fallback = (
            template.get("system")
            if default_lang == "system"
            else lang_entries.get(default_lang)
        )
        if fallback is None and lang_entries:
            fallback = next(iter(lang_entries.values()))
        texts = lang_entries.get(user_lang, fallback)
        if texts is None:
            raise ValueError(
                f"Notification template {template_id} has no usable language entry"
            )
        return texts

    @classmethod
    def _resolve_notification_entry(cls, payload, notification, user_lang):
        """Resolve one notification into its response entry, or None when the
        user has nothing to be shown for it."""
        entry = {
            "display": notification["display"],
            "action_id": notification["action_id"],
            "item_type": notification["item_type"],
            "template_id": notification["template_id"],
            "force_accept": notification["force_accept"],
            "notifications": [],
        }

        template_lang = None
        # A custom notification renders straight from its template, so it needs
        # one resolved even when the row also carries a compute function.
        if not notification.get("compute") or notification["action_id"] == "custom":
            template_lang = cls._template_in_user_lang(
                notification["template_id"], user_lang
            )
            entry["template"] = template_lang

        if notification["action_id"] == "custom":
            if NotificationsDataProcessed.get_user_notifications_data(
                payload["user_id"], "notified", notification["id"]
            ):
                return None
            notification_data_id = NotificationsDataProcessed.add_notification_data(
                {
                    "accepted_at": None,
                    "created_at": datetime.now().astimezone(pytz.UTC),
                    "item_id": payload["user_id"],
                    "item_type": "user",
                    "notification_id": notification["id"],
                    "notified_at": datetime.now().astimezone(pytz.UTC),
                    "status": "notified",
                    "user_id": payload["user_id"],
                    "vars": {},
                    "ignore_after": notification["ignore_after"],
                }
            )
            entry["notifications"].append(
                {
                    "id": notification_data_id,
                    "vars": {
                        "title": template_lang["title"],
                        "body": template_lang["body"],
                    },
                }
            )
        elif notification.get("compute"):
            func = cls.computed_functions_mapping.get(notification["compute"])
            if not func:
                log.error(
                    f"Notification compute function '{notification['compute']}' is "
                    "not registered in computed_functions_mapping and is ignored."
                )
                return None
            entry["notifications"] += func(payload, notification, user_lang)
        else:
            notifications_data = NotificationsDataProcessed.get_user_notifications_data(
                payload["user_id"], "pending", notification["id"], True
            )
            for notification_data in notifications_data:
                for key, value in notification_data["vars"].items():
                    if isinstance(value, (int, float)):
                        try:
                            notification_data["vars"][key] = datetime.fromtimestamp(
                                value
                            ).strftime("%d/%m/%Y %H:%M")
                        except ValueError:
                            pass
                entry["notifications"].append(
                    {
                        "id": notification_data["id"],
                        "text": safe_format(
                            template_lang["body"], **notification_data["vars"]
                        ),
                    }
                )
                NotificationsDataProcessed.update_notification_data(
                    {
                        "id": notification_data["id"],
                        "status": "notified",
                        "notified_at": datetime.now().astimezone(pytz.UTC),
                    }
                )

        return entry if entry["notifications"] else None

    @classmethod
    def get_user_trigger_notifications(cls, payload, trigger, display):
        """
        Gets a list of user_id trigger (login|start|stop|...) notifications

        Notifications can be:

        - computed now (and registered in notifications_data)
        - fetch from the already computed (in notifications_data, and updated in notifications_data)

        Will return a dict of orders with each one being a dict of item_types with each one being a list of notifications to be shown to the user:

        notifications = {
            0: {
                "custom": [
                    {
                        "action": "custom",
                        "title": "Custom notification",
                        "footer": "Please, read this carefully",
                        "force_accept": True,
                        "notifications": [
                            {
                                "id": "0000-000",
                                "title": "Scheduled maintenance",
                                "body": "On 2025-01-01 at 00:00:00 there will be a scheduled maintenance till 2025-01-12 at 00:00:00",
                            }
                        ],
                    }
                ],
            },
            9999: {
                "desktops": [
                    {
                        "action": "last_shutdown_agent",
                        "title": "Last shutdown agent",
                        "footer": "Please, shutdown your desktops properly, world will thank you",
                        "force_accept": True,
                        "notifications": [
                            {
                                "id": "0000-000",
                                "title": "Desktop not properly shutdown",
                                "body": "Desktop [desktop_name] last time was stopped by agent [agent_name] at [date]",
                            }
                        ],
                    },
                    {
                        "action": "unused_desktops",
                        "title": "Unused desktops",
                        "footer": "Please, delete unused desktops to free resources",
                        "force_accept": False,
                        "notifications": [
                            {
                                "id": "0000-000",
                                "title": "Unused desktop",
                                "body": "Desktop [desktop_name] has been unused for 30 days and moved to recicle bin. Will be deleted in 12 days",
                            }
                        ],
                    }
                ],
                "custom": [
                    {
                        "action": "custom",
                        "title": "Custom notification",
                        "footer": "Please, read this carefully",
                        "force_accept": True,
                        "notifications": [
                            {
                                "id": "0000-000",
                                "title": "Scheduled maintenance",
                                "body": "On 2025-01-01 at 00:00:00 there will be a scheduled maintenance till 2025-01-12 at 00:00:00",
                            }
                        ],
                    }
                ],
            },
            999999: {
                "custom": [
                    {
                        "action": "custom",
                        "title": "Custom notification",
                        "footer": "Please, read this carefully",
                        "force_accept": True,
                        "notifications": [
                            {
                                "id": "0000-000",
                                "title": "Happy holidays!",
                                "body": "We wish you a merry christmas and a happy new year!",
                            }
                        ],
                    }
                ],
            },
        }

        :param payload: The payload of the request
        :type payload: dict
        :param trigger: The trigger to get the notifications for
        :type trigger: str
        :param item_type: The type of the item
        :type item_type: str
        :param item_id: The id of the item
        :type item_id: str
        :return: A dict of item_types with each one being a list of notifications_data to be shown to the user
        :rtype: dict
        """

        all_notifications = cls.get_item_notifications_by_trigger(
            trigger, True, display
        )

        notifications = []
        # Filter only the allowed notifications
        for notification in all_notifications:
            if Alloweds.is_allowed(payload, notification, "notifications", True):
                notifications.append(notification)

        user_lang = UsersProcessed.get_user_language(payload["user_id"])

        ordered_notifications = {}

        orders = sorted(set([notification["order"] for notification in notifications]))
        # For each order in the notifications retrieve the notifications for the user
        for order in orders:
            ordered_notifications[order] = {}
            for notification in notifications:
                # Check if the notification must be ignored
                if notification.get(
                    "ignore_after", datetime(1970, 1, 1, tzinfo=pytz.UTC)
                ) != datetime(1970, 1, 1, tzinfo=pytz.UTC) and notification.get(
                    "ignore_after", datetime(1970, 1, 1, tzinfo=pytz.UTC)
                ) < datetime.now().astimezone(
                    pytz.UTC
                ):
                    continue
                if notification.get("order", 0) == order:
                    try:
                        entry = cls._resolve_notification_entry(
                            payload, notification, user_lang
                        )
                    except Exception:
                        log.error(
                            f"Notification {notification.get('id')} could not be "
                            f"resolved for trigger '{trigger}' and is skipped: "
                            f"{traceback.format_exc()}"
                        )
                        continue
                    if entry:
                        # item_type is not unique within an order, so the slot
                        # must be keyed on the notification id.
                        ordered_notifications[order][notification["id"]] = entry
            # Remove the order if it is empty
            if not ordered_notifications[order]:
                del ordered_notifications[order]

        return ordered_notifications

    @classmethod
    def get_notifications_by_action_id(cls, action_id, enabled=True):
        """
        Get the notifications by action id.

        :param action_id: The action id.
        :type action_id: str
        :param enabled: Filter by enabled notifications.
        :type enabled: bool
        :return: The notifications.
        :rtype: list
        """
        query = r.table(cls._rdb_table).get_all(action_id, index="action_id")
        if enabled is not None:
            query = query.filter({"enabled": enabled})
        with cls._rdb_context():
            return list(query.run(cls._rdb_connection))

    @classmethod
    @cached(cache=notifications_cache)
    def get_all_notifications(
        cls,
    ):
        with cls._rdb_context():
            return list(
                r.table(cls._rdb_table)
                .merge(
                    lambda notification: {
                        "template": r.table(NotificationTemplatesProcessed._rdb_table)
                        .get(notification["template_id"])
                        .default({"name": ""})
                        .pluck("name")["name"]
                    }
                )
                .run(cls._rdb_connection)
            )

    @staticmethod
    def _stored_ignore_after(value):
        """Epoch 0 is the "never expires" sentinel, and a naive timestamp is
        read as UTC — rethinkdb rejects timestamps with no timezone."""
        if not value:
            return r.epoch_time(0)
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=pytz.UTC)
        return value

    @classmethod
    def add_notification(cls, data):
        if not data.get("ignore_after"):
            data["ignore_after"] = r.epoch_time(0)
        else:
            data["ignore_after"] = cls._stored_ignore_after(data["ignore_after"])
        if not data.get("keep_time"):
            data["keep_time"] = 0
        with cls._rdb_context():
            result = r.table(cls._rdb_table).insert(data).run(cls._rdb_connection)
        notifications_cache.clear()
        return (result.get("generated_keys") or [data.get("id")])[0]

    @classmethod
    def delete_notification(cls, notification_id, delete_logs=True):
        with cls._rdb_context():
            result = (
                r.table(cls._rdb_table)
                .get(notification_id)
                .delete()
                .run(cls._rdb_connection)
            )
        if delete_logs:
            with cls._rdb_context():
                r.table("notifications_data").get_all(
                    notification_id, index="notification_id"
                ).delete().run(cls._rdb_connection)
        notifications_cache.clear()
        return result

    @classmethod
    def get_notification(cls, notification_id):
        with cls._rdb_context():
            notification = (
                r.table(cls._rdb_table).get(notification_id).run(cls._rdb_connection)
            )
        if notification is None:
            raise Error(
                "not_found",
                "Notification id not found: " + str(notification_id),
                description_code="not_found",
            )
        return notification

    @classmethod
    def update_notification(cls, notification_id, data):
        if "ignore_after" in data:
            data["ignore_after"] = cls._stored_ignore_after(data["ignore_after"])
        with cls._rdb_context():
            result = (
                r.table(cls._rdb_table)
                .get(notification_id)
                .update(data)
                .run(cls._rdb_connection)
            )
        notifications_cache.clear()
        return result
