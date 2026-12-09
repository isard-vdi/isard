#
#   IsardVDI - Open Source KVM Virtual Desktops based on KVM Linux and dockers
#   Copyright (C) 2025 Naomi Hidalgo Piñar, Miriam Melina Gamboa Valdez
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
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel


class StorageStatusEnum(str, Enum):
    """Enum for storage status"""

    ready = "ready"
    maintenance = "maintenance"
    recycled = "recycled"
    orphan = "orphan"
    deleted = "deleted"
    #: failed qemu-img check; damage_reason says whether it is a leak or a corruption
    damaged = "damaged"


class StoragePendingAction(str, Enum):
    """What a disk still needs done to it, found on the side by whoever read
    the file. A mark, not a status: the disk keeps serving."""

    #: qemu-img check reported leaked clusters (space, no data harm)
    repair_leaks = "repair_leaks"
    #: the disk is damaged and someone has to decide what to do with it
    review_damage = "review_damage"
    #: written into since it was last sparsified
    sparsify = "sparsify"
    #: the file allocates zeros its qcow2 does not hold as data
    dig_holes = "dig_holes"
    #: its parent moved and the backing pointer still names the old path
    rebase_backing = "rebase_backing"
    #: the stored qemu-img-info no longer describes the file
    remeasure = "remeasure"
    #: a recovery copy beside the disk that nothing needs any more
    delete_backup = "delete_backup"
    #: qemu-img check timed out or could not open the image: no verdict yet
    check_inconclusive = "check_inconclusive"
    #: a dig stopped after it began punching: the file must be checked again
    check_integrity = "check_integrity"
    #: the integrity pass could not reconcile the row with the database or the filesystem
    review_coherence = "review_coherence"
    #: on-disk disks still back onto this one though the database treats it as gone
    review_dependents = "review_dependents"
    #: a refresh did not find the file, so a find has to look for it
    find = "find"
    #: a verified copy waits beside the base for its descendants to stop
    swap_base = "swap_base"


class FormatSpecific(BaseModel):
    data: Dict[str, Any]
    type: str


class QemuImgChildInfo(BaseModel):
    actual_size: int
    children: List[Any] = []
    dirty_flag: bool
    filename: str
    format: str
    format_specific: FormatSpecific
    virtual_size: int


class QemuImgChild(BaseModel):
    info: QemuImgChildInfo
    name: str


class QemuImgFormatSpecific(BaseModel):
    data: Dict[str, Any]
    type: str


class QemuImgInfo(BaseModel):
    actual_size: int
    backing_filename: Optional[str]
    backing_filename_format: Optional[str]
    children: List[QemuImgChild] = []
    cluster_size: int
    dirty_flag: bool
    filename: str
    format: str
    format_specific: QemuImgFormatSpecific
    full_backing_filename: Optional[str]
    virtual_size: int


class StatusLog(BaseModel):
    status: str
    time: float
