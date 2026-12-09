#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: 2020-present David A. Greene <dag@obbligato.org>

# SPDX-License-Identifier: AGPL-3.0-or-later

# Copyright 2024 David A. Greene

# This file is part of git-project

# git-project is free software: you can redistribute it and/or modify it under
# the terms of the GNU Affero General Public License as published by the Free
# Software Foundation, either version 3 of the License, or (at your option) any
# later version.

# This program is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE. See the GNU Affero General Public License for more
# details.

# You should have received a copy of the GNU Affero General Public License along
# with git-project. If not, see <https://www.gnu.org/licenses/>.

import sys
from pathlib import Path


class GitProjectError(Exception):
    """An error to report to the user.

    Raise it from a command for a failure the user can act on. git-project
    prints message, which puts the program name in front, and exits with
    status, an int from 1 to 255. Any other status raises ValueError, since 0
    reads as success and the shell wraps the rest. See git_project.main.

    """

    def __init__(self, message, status=255):
        # bool is an int, but True would read as status 1 by accident.
        if (
            not isinstance(status, int)
            or isinstance(status, bool)
            or not 1 <= status <= 255
        ):
            raise ValueError(
                f"GitProjectError status must be an int from 1 to 255, not"
                f" {status!r}"
            )
        super().__init__(message)
        self._message = message
        self.status = status

    @property
    def message(self):
        command = Path(sys.argv[0]).name
        return f"{command}: {self._message}"
