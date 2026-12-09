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

"""The git-project run lifecycle.

main runs git-project and turns the result into an exit status. main_impl
does the work, in this order:

#. Find the repository from the current directory, and check the config
   file for repeated entries.
#. Take the active project's name from the program name, with any ``git-``
   prefix removed.
#. Build the active Project, without its defaults.
#. Load the plugins and call each one's ``add_class_hooks``, which receives
   the project.
#. Build the GitProject, now that the class hooks are in place.
#. Parse the command line. Every plugin's ``add_arguments`` runs, then every
   plugin's ``modify_arguments``. See git_project.commandline.
#. Write the project's missing defaults, branch and remote, unless the
   chosen command set ``write_project_defaults`` to False. See
   Project.set_defaults.
#. Call each plugin's ``initialize``.
#. Call the chosen command's ``func(git, gitproject, project, clargs)``.
#. Check the config file again, and return what ``func`` returned.

main exits with that value when it is an int, and with 0 otherwise. A
negative value -N, from a command killed by signal N, makes main die of
signal N, or exit with 128+N if the signal does not stop it. A
GitProjectError prints its message and exits with the error's status. See
git_project.plugin for what a plugin does at each step.

"""

import os
import signal
import sys
from pathlib import Path

import git_project


def main_impl(args=None):
    """The main entry point for the git-config tools."""

    if not args:
        args = sys.argv[1:]

    git = git_project.Git()

    git.validate_config()

    project_name = Path(sys.argv[0]).name

    prefix = "git-"
    if project_name.startswith(prefix):
        project_name = project_name[len(prefix) :]

    plugin_manager = git_project.PluginManager()

    # Only the parsed command knows whether it may write the config.
    project = git_project.Project.get(git, project_name, set_defaults=False)

    plugin_manager.load_plugins(git, project)

    # Now that class hooks have been added, instantiate objects.
    gp = git_project.GitProject.get(git)

    clargs = git_project.parse_arguments(
        git, gp, project, plugin_manager, args
    )

    # Before initialize, which may read them.
    if getattr(clargs, "write_project_defaults", True):
        project.set_defaults()

    plugin_manager.initialize_plugins(git, gp, project)

    rc = clargs.func(git, gp, project, clargs)

    git.validate_config()

    return rc


def main(args=None):
    try:
        rc = main_impl(args)
        if isinstance(rc, int) and rc < 0:
            # A command killed by signal N gives -N. Die of the same signal,
            # so that a shell running us in a loop sees the Ctrl-C and stops.
            sys.stdout.flush()
            sys.stderr.flush()
            try:
                signal.signal(-rc, signal.SIG_DFL)
            except (OSError, ValueError):
                pass
            else:
                os.kill(os.getpid(), -rc)
            raise SystemExit(128 - rc)
        # Only an int return is an exit code; command funcs may return a
        # domain object (e.g. the created Worktree), which must not turn a
        # successful run into a non-zero process exit.
        raise SystemExit(rc if isinstance(rc, int) else 0)
    except git_project.GitProjectError as exception:
        print(f"{exception.message}")
        raise SystemExit(exception.status) from None
