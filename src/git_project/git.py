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

import contextlib
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import NamedTuple

import progressbar
import pygit2

from .exception import GitProjectError
from .shell import capture_command


# Git commands
#
class Git:
    """A facade over a lower-level interface to git providing interfaces needed to
    implement git-project functionality.

    Git() attaches to the repository that holds the current directory, found
    the way git finds it. Outside any repository it still builds: has_repo
    answers False, and each method that needs the repository raises a
    GitProjectError that names the directory searched. reinit attaches to
    a different directory.

    config wraps the repository's git config as sections and items. Config
    objects read and write through it.

    remote_branch_exists and delete_remote_branch run the git CLI, as do
    clone and fetch_remote on an ssh url without a password. So they read
    ~/.ssh/config, check known_hosts and use the ssh agent. With ssh.id set
    they pass ~/.ssh/<id> to ssh as well. That replaces any GIT_SSH or
    core.sshCommand. A GIT_SSH_COMMAND in the environment takes
    precedence, and then ssh.id has no effect. Keepalives make ssh give up
    on a server that stops answering. A GIT_SSH_COMMAND, or without ssh.id
    a GIT_SSH or core.sshCommand, replaces them.

    clone and fetch_remote on any other url use libgit2. fetch_remote sees
    a remote's url after insteadOf rewriting, so only a clone url reaches
    ssh through a rewrite. If such a url reaches an ssh server, as one with
    a password does or a clone url rewritten to ssh, libgit2 authenticates with the keypair ssh.id
    names, ~/.ssh/<id> and ~/.ssh/<id>.pub. The key must have no
    passphrase, because git-project offers no passphrase and does not ask
    an ssh agent. Without ssh.id no keypair is offered, and the operation
    fails with a one-line error.

    """

    @staticmethod
    def _ssh_credentials(
        ssh_id, username_from_url, allowed_types, advice="set ssh.id"
    ):
        """Return the credentials to authenticate with, or None if we have none to
        offer. Name the keypair under ~/.ssh for the given ssh ID. Raise a
        GitProjectError that ends with advice when the remote asks for an ssh
        key and there is no ssh ID.

        """
        if ssh_id and allowed_types & pygit2.enums.CredentialType.SSH_KEY:
            return pygit2.Keypair(
                username_from_url,
                str(Path.home() / ".ssh" / f"{ssh_id}.pub"),
                str(Path.home() / ".ssh" / ssh_id),
                "",
            )
        elif allowed_types & pygit2.enums.CredentialType.USERNAME:
            return pygit2.Username(username_from_url)
        elif allowed_types & pygit2.enums.CredentialType.SSH_KEY:
            # pygit2 raises a TypeError on None and re-raises any
            # exception the callback raises.
            raise GitProjectError(
                f"cannot authenticate over ssh: no key to offer ({advice})"
            )
        return None

    class RemoteCallbacks(pygit2.RemoteCallbacks):
        def __init__(self, ssh_id: str | None, advice="set ssh.id"):
            self.started_transfer = False
            self.transfer_done = False

            self.started_deltas = False
            self.deltas_done = False

            self.null_oid = pygit2.Oid(
                hex="0000000000000000000000000000000000000000"
            )

            self.ssh_id = ssh_id
            self.advice = advice

        def credentials(self, url, username_from_url, allowed_types):
            return Git._ssh_credentials(
                self.ssh_id, username_from_url, allowed_types, self.advice
            )

        def sideband_progress(self, message):
            print(f"Remote: {message}")

        def transfer_progress(self, stats):
            if not self.started_transfer:
                self.started_transfer = True
                self.progress = progressbar.ProgressBar(
                    maxval=stats.total_objects
                )
                print(f"Receiving objects ({stats.total_objects})...")
                self.progress.start()

            if not self.transfer_done:
                self.progress.update(stats.received_objects)
                if stats.received_objects >= stats.total_objects:
                    self.progress.finish()
                    self.transfer_done = True

            if stats.total_deltas > 0 and not self.started_deltas:
                self.started_deltas = True
                print(f"Resolving deltas ({stats.total_deltas})...")
                self.progress = progressbar.ProgressBar(
                    maxval=stats.total_deltas
                )
                self.progress.start()

            if self.started_deltas and not self.deltas_done:
                self.progress.update(stats.indexed_deltas)
                if stats.indexed_deltas >= stats.total_deltas:
                    self.progress.finish()
                    self.deltas_done = True
                    print("")

        def update_tips(self, refname, old, new):
            if old != self.null_oid:
                print(f"{refname} {old!s} -> {new!s}")
            else:
                print(f"{refname} -> {new!s}")

    class Config:
        """Manage the git config for the current repository."""

        class ConfigSection:
            """Manage a specific section of the git config."""

            class ConfigItem:
                """Represent a key:value (multi-)pair."""

                def __init__(self, key):
                    self._key = key
                    # A dict, not a set, so values keep config file order.
                    self._values = {}

                @property
                def key(self):
                    """Return the key for this entry. The key is the name within a section for a
                    (multi-)value.

                    """
                    return self._key

                def is_empty(self):
                    """Return whether this key has no values."""
                    return len(self._values) == 0

                def itervalues(self):
                    """Iterate over the values of a multi-value key."""
                    yield from self._values

                def get_value(self):
                    """Get the single value of this key.  Raise an exception if there is more than
                    one value."""
                    if self.is_multival():
                        raise GitProjectError("Single value get for multival")
                    return next(iter(self._values))

                def has_value(self, value):
                    """Return whether the given value is in the item."""
                    return value in self._values

                def add_value(self, value):
                    """Add a value to this key, potentially turning it into a multi-value key."""
                    assert value not in self._values
                    self._values[value] = None

                def clear(self):
                    """Remove all values for this key."""
                    self._values.clear()

                def is_multival(self):
                    """Return whether this is a multi-value key."""
                    return len(self._values) > 1

                def remove_value(self, pattern):
                    """Remove the specified value from this key, leaving any other values in place."""
                    self._values = {
                        value: None
                        for value in self._values
                        if not re.search(pattern, value)
                    }

            def __init__(self, git, name, content_dict):
                self._git = git
                self._name = name
                self._items = {}
                for key, values in content_dict.items():
                    config_item = self.ConfigItem(self.itemname(key))
                    for value in values:
                        config_item.add_value(value)
                    self._items[self.itemname(key)] = config_item

            @property
            def name(self):
                """Return the name of this section."""
                return self._name

            def __iter__(self):
                yield from self._items.items()

            def itemname(self, key):
                """Return the full name of a key, including the section."""
                return self.name + "." + key

            def is_empty(self):
                return len(self._items) == 0

            def set_item(self, key, value):
                """Set key to value."""
                self._git._repo.config[self.itemname(key)] = value
                item = self._items.get(self.itemname(key), None)
                if not item:
                    item = self.ConfigItem(self.itemname(key))
                else:
                    item.clear()

                item.add_value(value)
                self._items[self.itemname(key)] = item

            def add_item(self, key, value):
                """Add a value to the given key, potentially turning it into a multi-value key."""
                if self.has_value(key, value):
                    return

                self._git._repo.config.set_multivar(
                    self.itemname(key), re.escape(value), value
                )
                item = self._items.get(self.itemname(key), None)
                if not item:
                    item = self.ConfigItem(self.itemname(key))
                item.add_value(value)
                self._items[self.itemname(key)] = item

            def has_item(self, key):
                """Return whether this key exists in this section."""
                return (
                    True
                    if self._items.get(self.itemname(key), None)
                    else False
                )

            def has_value(self, key, value):
                """Return whether this key with this values exists in this section."""
                item = self._items.get(self.itemname(key), None)
                if not item:
                    return False
                return item.has_value(value)

            def get_item(self, key):
                """Get the key:value pair for this key."""
                item = self._items.get(self.itemname(key), None)
                if not item:
                    return None
                return item.get_value()

            def iter_multival(self, key):
                """Iterate over the multiple values of the given key."""
                item = self._items.get(self.itemname(key), None)
                if item:
                    yield from item.itervalues()

            def rm_items(self, key):
                """Remove all values for the given key."""
                del self._items[self.itemname(key)]
                self._unset("--unset-all", self.itemname(key))

            def rm_item(self, key, pattern):
                """Remove the one local value matching pattern from the given
                key. Raise GitProjectError when pattern matches more than one
                local value.

                """
                item = self._items.get(self.itemname(key), None)
                if not item:
                    return
                self._unset("--unset", self.itemname(key), pattern)

                item.remove_value(pattern)
                if item.is_empty():
                    del self._items[self.itemname(key)]

            # No pygit2 interface for this.
            def _unset(self, flag, key, *pattern):
                """Run git config flag key [pattern] in the repository. Exit
                status 5 means nothing was removed. That is not an error when
                no value in the local config matches, as for a key set only in
                another config file. --unset also exits 5 when the pattern
                matches more than one local value, and that raises.

                """
                if self._git_config([flag, key, *pattern], (0, 5)) == 0:
                    return
                if not pattern:
                    return
                # git config --get-all exits 1 when nothing matches.
                local = ["--local", "--get-all", key, *pattern]
                if self._git_config(local, (0, 1)) == 0:
                    raise GitProjectError(
                        f"git config {shlex.join([flag, key, *pattern])}: "
                        "more than one local value matches"
                    )

            def _git_config(self, args, statuses):
                """Run git config with args in the repository and return its
                exit status. Raise when the status is not in statuses.

                """
                command = ["git", "config", *args]
                proc = subprocess.run(
                    command,
                    cwd=self._git._repo.path,
                    capture_output=True,
                    check=False,
                )
                if proc.returncode not in statuses:
                    stderr = proc.stderr.decode(errors="replace").strip()
                    raise GitProjectError(
                        f"{shlex.join(command)} exited with code "
                        f"{proc.returncode}: {stderr}"
                    )
                return proc.returncode

            # No pygit2 interface for this.
            def rm(self):
                """Remove this entire section from the config."""
                capture_command(
                    ["git", "config", "--remove-section", self.name]
                )

        def __init__(self, git, config):
            self._git = git
            self._sections = {}

            if self._git.has_repo():
                # First gather the contents of each section.  We do it this way
                # because iteratively adding key, value means will will call
                # add_entry for each item.  Since the underlying config already
                # contains everything, we don't want to call add_entry again and
                # add duplicates.  So we call a proper ConfigSection
                # intialization after gathering all the entries.
                sections = {}
                for entry in config:
                    section, key = entry.name.rsplit(".", 1)
                    if section not in sections:
                        sections[section] = {}
                    section_entry = sections[section]
                    if key not in section_entry:
                        section_entry[key] = {}
                    section_entry[key][entry.value] = None

                self._git.validate_config()
                for section_name, section_dict in sections.items():
                    config_section = self.ConfigSection(
                        self._git, section_name, section_dict
                    )
                    self._sections[section_name] = config_section
                self._git.validate_config()

        def get_section(self, section):
            """Get the named section from the config."""
            return self._sections.get(section, None)

        def iter_section_names(self):
            """Yield the name of each section in the config."""
            yield from list(self._sections)

        def rm_section(self, section_name):
            """Remove the named section from the config."""
            section = self.get_section(section_name)
            if section:
                section.rm()
                del self._sections[section_name]

        def set_item(self, section_name, key, value):
            """Set the value of key under section named by section_name to value."""
            section = self._sections.get(section_name, None)
            if not section:
                section = self.ConfigSection(self._git, section_name, {})
            section.set_item(key, value)
            self._sections[section_name] = section

        def add_item(self, section_name, key, value):
            """Add the value to key under section named by section_name to value,
            potentially turning it into a multi-value key.

            """
            section = self._sections.get(section_name, None)
            if not section:
                section = self.ConfigSection(self._git, section_name, {})
            if not section.has_value(key, value):
                section.add_item(key, value)
            self._sections[section_name] = section

        def iter_multival(self, section_name, key):
            """Iterate over the multiple values of the given multi-value key."""
            section = self.get_section(section_name)
            if section:
                yield from section.iter_multival(key)

        def has_item(self, section_name, key):
            """Return whether the named section has key in it."""
            section = self.get_section(section_name)
            if not section:
                return False
            return section.has_item(key)

        def get_item(self, section_name, key):
            """Get the value of the key in the named section."""
            section = self.get_section(section_name)
            if not section:
                return None
            return section.get_item(key)

        def rm_items(self, section_name, key):
            """Remove all values of the key in the named section."""
            section = self.get_section(section_name)
            if not section:
                return

            section.rm_items(key)

            if section.is_empty():
                del self._sections[section_name]

        def rm_item(self, section_name, key, pattern):
            """Remove all values matching pattern from the key in the named section."""
            section = self.get_section(section_name)
            if not section:
                return

            section.rm_item(key, pattern)

            if section.is_empty():
                del self._sections[section_name]

    # Repository-wide info
    def __init__(self):
        self.reinit(Path.cwd())

    def reinit(self, gitdir: Path | str):
        """Attach to the repository that holds gitdir, or to no repository.

        A caller may build a Git outside any repository.  Record the path we
        searched and leave the repository empty.  has_repo then answers False,
        and each repository accessor raises an error that names the path.

        If libgit2 cannot open the repository it finds, detach and raise
        GitProjectError. Each accessor then raises that same error.

        """
        self._search_path = Path(gitdir).resolve()
        self._open_error: str | None = None
        repo_path = pygit2.discover_repository(self._search_path)
        self._repository: pygit2.Repository | None
        if repo_path:
            try:
                repository = pygit2.Repository(repo_path)
            except pygit2.GitError as error:
                # libgit2 rejects a format it lacks, such as reftable refs.
                # Detach, so this Git does not keep a previous repository.
                self._repository = None
                self._config = None
                self._open_error = f"Cannot open the git repository: {error}"
                raise GitProjectError(self._open_error) from None
            self._repository = repository
            self._config: Git.Config | None = self.Config(
                self, self._repository.config
            )
            self.validate_config()
        else:
            self._repository = None
            self._config = None

    def _no_repository_error(self):
        """Return the error to raise when there is no repository."""
        if self._open_error is not None:
            return GitProjectError(self._open_error)
        return GitProjectError(
            f"No git repository at {self._search_path} or any parent"
        )

    @property
    def _repo(self):
        """Return the pygit2 repository.  Raise if there is none.

        Each accessor reads the repository through this property, so one guard
        gives them all the same legible error.

        """
        if self._repository is None:
            raise self._no_repository_error()
        return self._repository

    @property
    def config(self):
        """Return the config of the repository.

        Raise GitProjectError when there is no repository.

        """
        if self._repository is None or self._config is None:
            raise self._no_repository_error()
        return self._config

    def has_repo(self):
        """Return whether we are attached to a repository."""
        return self._repository is not None

    def reload_config(self):
        """Reload the config."""
        if self.has_repo():
            self._config = self.Config(self, self._repo.config)

    def get_ssh_id(self):
        """Return the ssh ID to use for this repository, the value of ssh.id in the
        git config. It names a keypair under ~/.ssh.

        """
        return self.config.get_item("ssh", "id")

    def is_bare_repository(self):
        """Return whether the configured repository is bare."""
        return self._repo.is_bare

    def get_main_branch(self):
        """Return the refname of the main branch.  Return none if we cannot determine a
        unique main branch.

        """
        main = ""
        nonmain_branches = []
        for refname in self.iterrefnames(["refs/heads"]):
            if refname == "refs/heads/main":
                main = refname
            elif refname == "refs/heads/master":
                if not main:
                    main = refname
            else:
                nonmain_branches.append(refname)

        if not main:
            if len(nonmain_branches) == 1:
                main = nonmain_branches[0]

        if main:
            return self.branch_name_to_refname(main)

        return None

    def workarea_is_clean(self):
        """Return whether the working copy has no changes, staged, unstaged or
        untracked. Ignored files do not count. A bare repository has no working
        copy, so it counts as clean.

        """
        if self.is_bare_repository():
            return True

        status = self._repo.status()
        for _filepath, flags in status.items():
            if flags != pygit2.GIT_STATUS_CURRENT:
                return False

        return True

    def get_gitdir(self):
        """Get the GITDIR directory."""
        return self._repo.path

    def get_git_common_dir(self):
        """Get the GIT_COMMON_DIR directory."""
        if not self.get_current_worktree():
            return self.get_gitdir()

        worktree_gitdir = Path(self._repo.path)

        commondir_filename = worktree_gitdir / "commondir"

        with open(commondir_filename) as commondir_file:
            commondir = commondir_file.read().strip()

        # Plain git writes a path relative to the worktree's gitdir.
        return str((worktree_gitdir / commondir).resolve())

    # Entries git leaves in a worktree's own gitdir while an operation is
    # under way there. git keeps each per worktree, never shared through the
    # common dir.
    OPERATIONS = (
        "MERGE_HEAD",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
        "BISECT_LOG",
        "rebase-merge",
        "rebase-apply",
        "sequencer",
    )

    @staticmethod
    def _common_dir_of(gitdir):
        """Return the resolved common dir of the repository whose gitdir is
        gitdir."""
        gitdir = Path(gitdir)
        try:
            commondir = (gitdir / "commondir").read_text().strip()
        except FileNotFoundError:
            return gitdir.resolve()
        return (gitdir / commondir).resolve()

    def _worktree_gitdir(self, worktree):
        """Return the gitdir of the worktree that holds the path worktree.
        Raise GitProjectError if no repository holds it, or if the
        repository that does is not this one.

        """
        try:
            gitdir = Path(pygit2.Repository(str(worktree)).path)
        except pygit2.GitError as error:
            raise GitProjectError(
                f"{worktree} is not in a git repository: {error}"
            ) from error
        common_dir = self._common_dir_of(self._repo.path)
        if self._common_dir_of(gitdir) != common_dir:
            raise GitProjectError(
                f"{worktree} is not in the repository at {common_dir}"
            )
        return gitdir

    def get_operations_in_progress(self, worktree):
        """Return the entries of OPERATIONS present in the gitdir of the
        worktree that holds the path worktree, in the order OPERATIONS
        lists them. An empty list means no operation is under way there.
        rebase-apply also marks a git am, which git distinguishes by
        writing rebase-apply/applying for am and rebase-apply/rebasing for
        a rebase. A bare repository path is accepted and returns an empty
        list. Raise GitProjectError if no repository holds worktree, or if
        the repository that does is not this one.

        """
        gitdir = self._worktree_gitdir(worktree)
        return [
            name for name in self.OPERATIONS if os.path.lexists(gitdir / name)
        ]

    def get_rebase_head_name(self, worktree):
        """Return the refname a rebase under way in the worktree that holds
        the path worktree is rebasing, or "detached HEAD" if it started
        from one. Return None if no rebase is under way there or git has
        not recorded the name. A bare repository path is accepted and
        returns None. Raise GitProjectError if no repository holds
        worktree, or if the repository that does is not this one.

        """
        gitdir = self._worktree_gitdir(worktree)
        for name in ("rebase-merge", "rebase-apply"):
            try:
                text = (gitdir / name / "head-name").read_text(
                    encoding="utf-8", errors="replace"
                )
            except OSError:
                continue
            if text.strip():
                return text.strip()
        return None

    def _worktree_paths(self):
        """Yield the name and resolved path of each worktree, skipping a
        broken one."""
        for name in self._repo.list_worktrees():
            # A broken worktree must not stop a command run from another.
            try:
                path = self._repo.lookup_worktree(name).path
            except (pygit2.GitError, OSError):
                continue
            # An empty gitdir file reads as ".", which resolves to the cwd.
            if not os.path.isabs(path):
                continue
            yield name, Path(path).resolve()

    def get_current_worktree(self):
        """Return the name of the current worktree or None if we are not in a
        worktree."""
        cwd = Path.cwd().resolve()
        # See if this is a worktree.
        for name, path in self._worktree_paths():
            if path == cwd or cwd.is_relative_to(path):
                return name

        return None

    def get_working_copy_root(self):
        """Get the root of the current working copy."""
        cwd = Path.cwd().resolve()

        # See if this is a worktree.
        for _name, path in self._worktree_paths():
            if path == cwd or cwd.is_relative_to(path):
                return str(path)

        # See if we have a GITDIR somewhere along the way.
        gitdir = Path(self._repo.path).resolve()
        while True:
            if gitdir != cwd and gitdir.is_relative_to(cwd):
                return cwd
            parent = cwd.parent
            if parent == cwd:
                break
            cwd = parent

        # We didn't find a matching worktree or a gitdir relative to the current
        # path.  Gibe up.
        return None

    class WorktreeEntry(NamedTuple):
        """A worktree as ``git worktree list`` reports it.

        path: The resolved path of the worktree, or of a bare repository.

        refname: The refname of the checked-out branch, or None when HEAD is
        detached or the repository is bare.

        head: The oid HEAD points to, or None when the repository is bare or
        the branch has no commits.

        bare, locked, prunable: Whether git reports the entry so.

        """

        path: Path
        refname: str | None
        head: str | None
        bare: bool
        locked: bool
        prunable: bool

    @classmethod
    def _parse_worktree_entries(cls, output):
        """Return a WorktreeEntry for each record in the bytes output of
        ``git worktree list --porcelain -z``, skipping one with no absolute
        path.

        """
        entries = []
        for record in os.fsdecode(output).split("\0\0"):
            fields = {}
            for item in record.split("\0"):
                key, _, value = item.partition(" ")
                if key:
                    fields[key] = value
            path = fields.get("worktree", "")
            if not os.path.isabs(path):
                continue
            head = fields.get("HEAD")
            if head is not None and not head.strip("0"):
                head = None
            entries.append(
                cls.WorktreeEntry(
                    path=Path(path).resolve(),
                    refname=fields.get("branch"),
                    head=head,
                    bare="bare" in fields,
                    locked="locked" in fields,
                    prunable="prunable" in fields,
                )
            )
        return entries

    def get_worktree_entries(self):
        """Return a WorktreeEntry for each worktree of the repository, the main
        worktree or bare repository first, as ``git worktree list`` orders
        them. Raise GitProjectError if git fails and OSError if git cannot
        run.

        """
        command = [
            "git",
            "--git-dir",
            self._repo.path,
            "worktree",
            "list",
            "--porcelain",
            "-z",
        ]
        # An inherited GIT_COMMON_DIR would list another repository's
        # worktrees despite --git-dir.
        env = dict(os.environ)
        for name in self._REPOSITORY_ENV:
            env.pop(name, None)
        proc = subprocess.run(
            command, capture_output=True, check=False, env=env
        )
        if proc.returncode != 0:
            stderr = proc.stderr.decode(errors="replace").strip()
            raise GitProjectError(
                f"{shlex.join(command)} exited with code "
                f"{proc.returncode}: {stderr}"
            )
        return self._parse_worktree_entries(proc.stdout)

    def get_current_refname(self):
        """Get the refname of HEAD."""
        reference = self._repo.lookup_reference_dwim("HEAD")
        return reference.name

    # Low-level committish info, can be branches, hashes, etc.

    def committish_to_ref(self, committish):
        """Translate a committish to a reference object."""
        _commit, ref = self._repo.resolve_refish(committish)
        return ref

    def committish_to_refname(self, committish):
        """Translate a committish to a refname."""
        return self.committish_to_ref(committish).name

    def branch_or_committish_ref(self, committish):
        """Translate a committish to a reference object, or None for one with no
        ref, such as a SHA. A branch wins over a tag of the same name."""
        try:
            branch = self._repo.branches.get(committish)
        except pygit2.InvalidSpecError:
            # Not a branch name at all, such as master~1.
            branch = None
        if branch is not None:
            return branch
        return self.committish_to_ref(committish)

    def get_committish_commit(self, committish):
        """Get the commit object for a committish."""
        commit = self._repo.revparse_single(committish)
        return commit

    def get_committish_oid(self, committish):
        """Get an opaque object id of a committish commit."""
        return self.get_committish_commit(committish).id

    def committish_exists(self, committish):
        """Return whether the committish exists in the repository."""
        # Read the repository before the try. The except below would
        # otherwise swallow the no-repository error and answer False, which
        # says the committish is absent rather than that there is nothing to
        # look in.
        repo = self._repo
        try:
            repo.revparse_single(committish)
            return True
        except Exception:
            return False

    def is_strict_ancestor(self, committish, descendant):
        """Return whether the given committish is an ancestor of the given descendant
        committish.  If committish and descendant are the same there is no
        ancestor relationship.

        """
        committish_oid = self._repo.revparse_single(committish).id
        descendant_oid = self._repo.revparse_single(descendant).id
        return self._repo.descendant_of(descendant_oid, committish_oid)

    def fork_point(self, target, branch):
        """Return the commit id, a hex string, where branch forked from
        target as git merge-base --fork-point finds it in target's reflog.
        Return None if it finds none. Target must be a ref name, since the
        search reads its reflog. Raise GitProjectError if target is a
        commit id or a bad or ambiguous name, or if git cannot run, fails
        or times out.

        """
        # libgit2 has no fork-point search. Plain merge-base is not tried,
        # so a caller knows which one answered.
        command = [
            "git",
            "--git-dir",
            self._repo.path,
            "merge-base",
            "--fork-point",
            "--end-of-options",
            target,
            branch,
        ]
        failure = f"cannot find the fork point of {branch} from {target}"
        try:
            result = self._run_git_cli(
                command, self.LOCAL_TIMEOUT, capture_stderr=True
            )
        except subprocess.TimeoutExpired:
            raise GitProjectError(
                f"{failure}: timed out after {self.LOCAL_TIMEOUT} seconds"
            ) from None
        except OSError:
            raise GitProjectError(f"{failure}: cannot run git") from None
        oid = result.stdout.strip()
        if result.returncode == 1 and not oid:
            return None
        if result.returncode != 0:
            raise GitProjectError(f"{failure}: {self._error_detail(result)}")
        return oid

    # Operations on remotes

    def get_remote_url(self, remote):
        """Get the URL for the given remote."""
        return self._repo.remotes[remote].url

    def set_remote_fetch_refspecs(self, remote, refspecs):
        """Set the refspec list for the given remote to refspecs."""
        if isinstance(refspecs, str):
            refspecs = [refspecs]

        self.config.rm_items(f"remote.{remote}", "fetch")
        for refspec in refspecs:
            self._repo.remotes.add_fetch(remote, refspec)

    def get_remote_fetch_refspecs(self, remote):
        """Get the list of refspecs for the given remote."""
        return self._repo.remotes[remote].fetch_refspecs

    def fetch_remote(self, remote):
        """Fetch all refspecs from the given remote. Raise GitProjectError if
        the git CLI fails to fetch from an ssh url.

        """
        url = self.get_remote_url(remote)
        failure = f"cannot fetch from remote {remote}"
        # A remote with only a pushurl has no url.
        if (
            url is not None
            and self._is_ssh_url(url, failure)
            and urllib.parse.urlsplit(url).password is None
        ):
            command = [
                "git",
                *self._ssh_command_config(
                    self.get_ssh_id(), self._repo.config
                ),
                # libgit2 neither runs maintenance nor fetches submodules.
                "-c",
                "maintenance.auto=false",
                "--git-dir",
                self._repo.path,
                "fetch",
                "--quiet",
                "--no-recurse-submodules",
                "--",
                remote,
            ]
            self._run_transfer(
                command,
                failure,
                self.TRANSFER_TIMEOUT,
                cwd=self._repo.workdir or self._repo.path,
            )
            return
        callbacks = Git.RemoteCallbacks(self.get_ssh_id())
        self._repo.remotes[remote].fetch(callbacks=callbacks)

    # Info on refs.

    @staticmethod
    def refname_to_branch_name(refname):
        """Translate a refname to a branch name."""
        prefix = "refs/heads/"
        if refname.startswith(prefix):
            return refname[len(prefix) :]
        prefix = "refs/remotes/"
        if refname.startswith(prefix):
            return refname[len(prefix) :]
        return refname

    @staticmethod
    def branch_name_to_refname(branch_name):
        """Translate a branch name to a refname."""
        prefix = "refs/heads/"
        if branch_name.startswith(prefix):
            return branch_name
        return prefix + branch_name

    def branch_refname(self, branch_name):
        """Return the refname of the local or remote-tracking branch with the
        given name."""
        return self._repo.branches[branch_name].name

    def get_remote_fetch_refname(self, refname, remote):
        """Get the refname on the remote side for a fetch of the given local refname."""
        # FIXME: pygit2 should expose this.
        fetch_direction = 0
        remote = self._repo.remotes[remote]
        for refspec_id in range(0, remote.refspec_count):
            refspec = remote.get_refspec(refspec_id)
            if refspec.direction == fetch_direction and refspec.src_matches(
                refname
            ):
                remote_refname = refspec.transform(refname)
                return remote_refname

        return None

    def get_remote_push_refname(self, refname, remote):
        """Get the refname on the remote side for a push of the given local refname."""
        # FIXME: pygit2 should expose this.
        push_direction = 1
        remote = self._repo.remotes[remote]
        for refspec_id in range(0, remote.refspec_count):
            refspec = remote.get_refspec(refspec_id)
            if refspec.direction == push_direction and refspec.src_matches(
                refname
            ):
                remote_refname = refspec.transform(refname)
                return remote_refname

        return None

    def get_remote_fetch_refname_oid(self, refname, remote):
        """Get the opaque object ID of the remote fetch refname of the given local
        refname."""
        remote_refname = self.get_remote_fetch_refname(refname, remote)
        if remote_refname:
            return self.get_committish_oid(remote_refname)

        return None

    def get_remote_push_refname_oid(self, refname, remote):
        """Get the opaque object ID of the remote push refname of the given local
        refname."""
        remote_refname = self.get_remote_push_refname(refname, remote)
        if remote_refname:
            return self.get_committish_oid(remote_refname)

        return None

    def committish_is_pushed(self, committish, remote):
        """Return whether the given committish is pushed to the given remote.  If the
        given committish has no remote refname, it is not considered pushed,
        though note that the commits pointed to by commitish may in fact exist
        on the remote under another branch.

        """
        ref = self.branch_or_committish_ref(committish)
        if ref is None:
            return False
        refname = ref.name
        local_oid = self.get_committish_oid(refname)
        remote_refname = self.get_remote_push_refname(refname, remote)
        if not self.committish_exists(remote_refname):
            return False
        remote_oid = self.get_committish_oid(remote_refname)
        if remote_oid:
            if local_oid == remote_oid or self._repo.descendant_of(
                remote_oid, local_oid
            ):
                # local_oid is reachable from remote_oid,
                return True

        return False

    def refname_is_merged(self, refname, target):
        """Return whether commits pointed to by the given refname are accessible from
        the given target branch.  The target is a branch name or refname.  Any
        other committish, such as a tag or a SHA, gives False.

        """
        target_branch = self.refname_to_branch_name(target)
        if target_branch not in self._repo.branches:
            return False
        if not target.startswith("refs/"):
            # revparse would pick a tag of the same name over the branch.
            target = self.branch_refname(target_branch)

        ref_oid = self.get_committish_oid(refname)
        target_oid = self.get_committish_oid(target)
        return ref_oid == target_oid or self._repo.descendant_of(
            target_oid, ref_oid
        )

    def iterrefnames(self, patterns):
        """Iterate over all of the refnames matching the given pattern."""
        if isinstance(patterns, str):
            patterns = [patterns]

        for refname in self._repo.references:
            for pattern in patterns:
                if refname.startswith(pattern):
                    yield refname

    def iterbranches(self):
        """Iterate over all of the repository's branches."""
        yield from self._repo.branches

    # Higher-level commands.

    def detach_head(self):
        """Cause HEAD to be detached."""
        head_ref = self.get_committish_commit("HEAD")
        if not self.is_bare_repository():
            self._repo.checkout_tree(head_ref)
        self._repo.set_head(head_ref.id)

    def head_is_detached(self):
        """Return whether HEAD is detached."""
        return self._repo.head_is_detached

    def create_branch(self, branch_name, committish):
        """Create a branch with the given name pointing to committish."""
        commit = self.get_committish_commit(committish)
        # Just in case
        branch_name = self.refname_to_branch_name(branch_name)
        self._repo.branches.create(branch_name, commit)

    def get_current_branch(self):
        """Get the currently-checked-out branch."""
        if self.head_is_detached():
            return None
        return self.refname_to_branch_name(self.get_current_refname())

    def set_branch_upstream(self, branch_name, remote_branch_name):
        """Set the upstream of branch_name to remote_branch_name."""
        branch_name = self.refname_to_branch_name(branch_name)
        if remote_branch_name:
            remote_branch_name = self.refname_to_branch_name(
                remote_branch_name
            )

        branch = self._repo.branches[branch_name]

        remote_branch = None
        if remote_branch_name:
            remote_branch = self._repo.branches[remote_branch_name]

        branch.upstream = remote_branch

    def get_branch_upstream(self, branch_name):
        """Get the upstream branch of the given local branch."""
        branch_name = self.refname_to_branch_name(branch_name)
        branch = self._repo.branches[branch_name]
        result = None
        if branch.upstream:
            result = branch.upstream.branch_name
        return result

    def clone(self, url, ssh_id=None, path=None, bare=False):
        """Clone a repository at the given url, making a bare clone if
        specified. Use the ssh ID if one is given. A clone runs before there
        is a repository config to read one from, so the caller supplies it.

        An ssh url without a password clones through the git CLI. If that
        fails, raise GitProjectError with git's error and leave no partial
        clone. The result has the layout a libgit2 clone gives. Each remote
        branch has a remote-tracking branch, and the remote's default branch
        is the one local branch and tracks origin. Any other url clones
        through libgit2, which offers no key without an ssh ID.

        The clone of an empty remote points HEAD at the branch the remote's
        unborn HEAD names, as git clone does, and a clone with a work tree
        makes that branch track origin. For a url that may carry a
        credential, a remote that cannot be asked, or a remote HEAD that
        names no branch, it warns and uses init.defaultBranch, else master. A url may carry a credential
        if it has a password, or is not ssh and has a username or a query.

        """
        # Not the url itself, which may hold a password.
        is_ssh = self._is_ssh_url(url, "cannot clone")
        parts = urllib.parse.urlsplit(url)
        has_password = parts.password is not None
        use_cli = is_ssh and not has_password
        # Over https a token can be the username, or a query can sign the
        # url, and argv is readable by every local user.
        may_hold_credential = has_password or (
            not is_ssh and (parts.username is not None or bool(parts.query))
        )
        parsed_url = urllib.parse.urlparse(url)
        url_path = Path(parsed_url.path).resolve()
        url_name = url_path.name
        target_path = path if path else str(Path.cwd() / url_name)
        # So that Ctrl-C while asking for the remote HEAD removes only what
        # the clone made.
        target = Path(target_path)
        reused = target.exists()
        created = []
        directory = target
        while not directory.exists():
            created.insert(0, directory)
            directory = directory.parent

        if use_cli:
            repository = self._clone_ssh(url, ssh_id, target_path, bare)
        else:
            # libgit2 reaches ssh here only through a password in the url or
            # an insteadOf rewrite. The ssh url with no password goes through
            # the git CLI, which needs no ssh ID.
            callbacks = Git.RemoteCallbacks(
                ssh_id,
                "use the ssh url, without a password, rather than one"
                " rewritten to ssh",
            )
            repository = pygit2.clone_repository(
                url, target_path, bare, callbacks=callbacks
            )
        if not any(repository.references):
            probe_url = None
            if not may_hold_credential:
                probe_url = url
                if not is_ssh and "://" not in url:
                    # The probe runs elsewhere, so a relative path must not
                    # be read against its directory.
                    probe_url = str(Path(url).absolute())
            try:
                self._set_empty_clone_head(repository, probe_url, ssh_id, bare)
            except KeyboardInterrupt:
                self._remove_clone(target, reused, created)
                raise
        self._repository = repository
        self._config = self.Config(self, self._repository.config)

        return str(Path(target_path).resolve())

    def _set_empty_clone_head(self, repository, url, ssh_id, bare):
        """Point the HEAD of repository, an empty clone, at the branch the
        remote's HEAD names, and unless bare make that branch track origin.
        Ask the remote at url, unless url is None, and fall back with a
        warning to init.defaultBranch, else master.

        """
        branch = None
        reason = "the url may hold a credential"
        if url is not None:
            # Only `git clone` reads an unborn HEAD. ls-remote prints nothing
            # for it, and neither fetch nor libgit2 sets it.
            command = [
                "git",
                *self._ssh_command_config(ssh_id, repository.config),
                "-c",
                "maintenance.auto=false",
                "clone",
                "--bare",
                "--quiet",
                # The remote may have stopped being empty. A local clone
                # ignores --depth without --no-local.
                "--no-local",
                "--depth=1",
                "--no-tags",
                "--",
                url,
            ]
            # The clone has already succeeded, so a failed probe falls back
            # rather than failing it.
            try:
                with tempfile.TemporaryDirectory() as scratch:
                    probe = Path(scratch) / "probe.git"
                    command.append(str(probe))
                    self._run_transfer(
                        command,
                        "cannot read the remote HEAD",
                        self.REMOTE_TIMEOUT,
                        cwd=scratch,
                    )
                    head = pygit2.Repository(str(probe)).references["HEAD"]
                    if head.type == pygit2.enums.ReferenceType.SYMBOLIC:
                        branch = head.target
                    else:
                        reason = "the remote HEAD names no branch"
            except GitProjectError as error:
                reason = str(error)
            except (pygit2.GitError, OSError) as error:
                reason = f"cannot read the remote HEAD: {error}"
        if branch is None:
            initial = "master"
            if "init.defaultBranch" in repository.config:
                initial = repository.config["init.defaultBranch"] or initial
            branch = self.branch_name_to_refname(initial)
            # A url that may hold a credential is never probed, so git's
            # error cannot show one.
            print(
                f"warning: {reason}, so HEAD names {initial}",
                file=sys.stderr,
            )
        repository.set_head(branch)
        # libgit2 makes its initial branch track origin, even in a bare clone.
        local = pygit2.Config(str(Path(repository.path) / "config"))
        for key in {e.name for e in local if e.name.startswith("branch.")}:
            del local[key]
        if not bare:
            name = self.refname_to_branch_name(branch)
            local[f"branch.{name}.remote"] = "origin"
            local[f"branch.{name}.merge"] = branch

    def _clone_ssh(self, url, ssh_id, target_path, bare):
        """Clone url to target_path with the git CLI and return the opened
        repository.

        """
        failure = f"cannot clone {url}"
        target = Path(target_path)
        # Directories this clone created, outermost first. Cleanup removes
        # only these, never one that already existed.
        created = []
        reused = False

        try:
            try:
                missing = []
                parent = target.parent
                while not parent.exists():
                    missing.append(parent)
                    parent = parent.parent
                for directory in reversed(missing):
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(directory)
                        created.append(directory)
                try:
                    os.mkdir(target)
                    created.append(target)
                except FileExistsError:
                    if not target.is_dir() or any(target.iterdir()):
                        raise GitProjectError(
                            f"{failure}: {target_path} exists and is not an"
                            " empty directory"
                        ) from None
                    reused = True
            except OSError as error:
                raise GitProjectError(
                    f"{failure}: cannot create {target_path}:"
                    f" {error.strerror}"
                ) from None

            try:
                # `git clone --bare` keeps no remote-tracking branches and no
                # upstream. Build the layout libgit2 gives a clone instead.
                repo = pygit2.init_repository(target_path, bare=bare)
                repo.remotes.create("origin", url)
                # --git-dir keeps the caller's repository and its config out
                # of both calls.
                git = [
                    "git",
                    *self._ssh_command_config(ssh_id, repo.config),
                    # libgit2 neither runs maintenance nor fetches submodules.
                    "-c",
                    "maintenance.auto=false",
                    "--git-dir",
                    repo.path,
                ]
                cwd = repo.workdir or repo.path
                result = self._run_transfer(
                    [
                        *git,
                        "ls-remote",
                        "--symref",
                        "--",
                        "origin",
                        "HEAD",
                        "refs/heads/*",
                    ],
                    failure,
                    self.REMOTE_TIMEOUT,
                    cwd=cwd,
                )
                head_branch = None
                head_oid = None
                heads = []
                for line in result.stdout.splitlines():
                    value, _, name = line.partition("\t")
                    if value.startswith("ref: "):
                        if name == "HEAD" and value.startswith(
                            "ref: refs/heads/"
                        ):
                            head_branch = value[len("ref: refs/heads/") :]
                    elif name == "HEAD":
                        head_oid = value
                    elif name.startswith("refs/heads/"):
                        heads.append((name[len("refs/heads/") :], value))

                refspecs = ["+refs/heads/*:refs/remotes/origin/*"]
                if head_branch is None and head_oid:
                    # When a server sends no symref, HEAD's branch is a
                    # guess. libgit2 takes the first branch at HEAD's commit,
                    # unless the initial branch is one of them.
                    candidates = [
                        name for name, oid in heads if oid == head_oid
                    ]
                    initial = "master"
                    if "init.defaultBranch" in repo.config:
                        initial = repo.config["init.defaultBranch"] or initial
                    if initial in candidates:
                        head_branch = initial
                    elif candidates:
                        head_branch = candidates[0]
                    else:
                        # The fetch must bring a commit no branch points at.
                        refspecs.append("HEAD")
                self._run_transfer(
                    [
                        *git,
                        "fetch",
                        "--quiet",
                        "--no-recurse-submodules",
                        "--",
                        "origin",
                        *refspecs,
                    ],
                    failure,
                    self.TRANSFER_TIMEOUT,
                    cwd=cwd,
                )
                tracking = f"refs/remotes/origin/{head_branch}"
                if head_branch and tracking in repo.references:
                    commit = repo.references[tracking].peel(pygit2.Commit)
                    branch = repo.branches.local.create(head_branch, commit)
                    branch.upstream = repo.branches.remote[
                        f"origin/{head_branch}"
                    ]
                    repo.references.create(
                        "refs/remotes/origin/HEAD", tracking, force=True
                    )
                    repo.set_head(branch.name)
                elif head_oid:
                    try:
                        repo.set_head(pygit2.Oid(hex=head_oid))
                    except (pygit2.GitError, KeyError, ValueError):
                        # HEAD can move between the ls-remote and the fetch.
                        raise GitProjectError(
                            f"{failure}: cannot check out the remote HEAD"
                            f" {head_oid}"
                        ) from None
                if not bare and not repo.head_is_unborn:
                    repo.checkout_head()
            except (pygit2.GitError, ValueError) as error:
                raise GitProjectError(f"{failure}: {error}") from None
        except BaseException:
            self._remove_clone(target, reused, created)
            raise
        return repo

    @staticmethod
    def _remove_clone(target, reused, created):
        """Remove the clone at target, keeping every directory that existed
        before it. reused says target was an empty directory before the
        clone, and created lists the directories the clone made, outermost
        first.

        """
        # A failed cleanup must not replace the error that caused it.
        if reused:
            # It was empty before the clone began, so take what it holds
            # now as the clone's.
            with contextlib.suppress(OSError):
                for child in target.iterdir():
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        with contextlib.suppress(OSError):
                            child.unlink()
        for directory in reversed(created):
            if directory == target:
                shutil.rmtree(directory, ignore_errors=True)
            else:
                with contextlib.suppress(OSError):
                    os.rmdir(directory)

    def checkout(self, committish):
        """Make the given committish active in the current worktree. One with
        no ref, such as a SHA, detaches HEAD at its commit, as git checkout
        does."""
        ref = self.branch_or_committish_ref(committish)
        if ref is None:
            commit = self.get_committish_commit(committish).peel(pygit2.Commit)
            self._repo.checkout_tree(commit)
            self._repo.set_head(commit.id)
            return
        self._repo.checkout(ref.name)

    def add_worktree(self, name, path, committish):
        """Add a worktree at the given path pointing to the given committish.  Name it
        with the given name to use as a handle. Raise GitProjectError, before
        creating anything, for a committish that is not a local branch, such as
        a SHA or a tag.

        """
        ref = self.branch_or_committish_ref(committish)
        if ref is None or not ref.name.startswith("refs/heads/"):
            raise GitProjectError(
                f"Cannot add worktree {name} at {committish}, "
                "which is not a local branch"
            )
        parent_path = Path(path).parent
        if not parent_path.exists():
            os.makedirs(parent_path)
        self._repo.add_worktree(name, path, ref)

    def prune_worktree(self, name):
        """Remove the given worktree if its working copy has been deleted.  Raise an
        exception if the working copy still exists.

        """
        worktree = self._repo.lookup_worktree(name)
        if os.path.exists(worktree.path):
            raise GitProjectError(f"Will not prune existing worktree {name}")

        # Prune the worktree. For some reason, libgit2 treats a worktree as
        # valid unless both the worktree directory and data dir under
        # $GIT_DIR/worktrees are gone. This doesn't make much sense since the
        # normal usage involves removing the worktree directory and then
        # pruning. So, for now we have to force the prune. This may be something
        # to take up with libgit2.
        worktree.prune(True)

    def update_symbolic_ref(self, name, committish):
        """Make symbolic ref name point to committish.  This is primarily used to update
        HEAD. Raise GitProjectError for a committish with no ref, such as a
        SHA, since a symbolic ref can only point at another ref.

        """
        target = self.branch_or_committish_ref(committish)
        if target is None:
            raise GitProjectError(
                f"Cannot point {name} at {committish}, which names no ref"
            )
        ref = self._repo.references.get(name)
        if ref:
            ref.set_target(
                target.name, f"Reset {name} to {committish} for worktree"
            )

    def delete_branch(self, branch_name):
        """Delete the named branch."""
        # TODO: Check that it's actually a branch.
        branch_name = self.refname_to_branch_name(branch_name)
        self._repo.branches.delete(branch_name)

    # A remote call through the git CLI gives up after this many seconds.
    REMOTE_TIMEOUT = 60
    # A local git call through _run_git_cli gives up after this many seconds.
    LOCAL_TIMEOUT = 60
    # A clone or fetch moves the history, so it gets longer. The ssh
    # keepalive catches a dead link, so this only backs it up.
    TRANSFER_TIMEOUT = 6 * 60 * 60
    # ssh gives up on a server that stops answering these probes.
    _SSH_KEEPALIVE = "-o ServerAliveInterval=15 -o ServerAliveCountMax=4"

    _REPOSITORY_ENV = (
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CONFIG",
        "GIT_OBJECT_DIRECTORY",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_IMPLICIT_WORK_TREE",
        "GIT_GRAFT_FILE",
        "GIT_INDEX_FILE",
        "GIT_NO_REPLACE_OBJECTS",
        "GIT_REPLACE_REF_BASE",
        "GIT_PREFIX",
        "GIT_SHALLOW_FILE",
        "GIT_COMMON_DIR",
    )

    @staticmethod
    def _is_ssh_url(url, failure):
        """Return whether git would reach url over ssh. Raise GitProjectError,
        prefixed with failure, if url cannot be parsed.

        """
        # git hands <helper>::<address> to a remote helper.
        if re.match(r"[A-Za-z][A-Za-z0-9+.-]*::", url):
            return False
        if "://" in url:
            try:
                scheme = urllib.parse.urlsplit(url).scheme.lower()
            except ValueError:
                # Not the url itself, which may hold a password.
                raise GitProjectError(
                    f"{failure}: cannot parse the url"
                ) from None
            return scheme in {"ssh", "git+ssh", "ssh+git"}
        # git reads a slash before the first colon as a local path, so use
        # the scp form, host:path.
        host, colon, _ = url.partition(":")
        return bool(colon) and bool(host) and "/" not in host

    @classmethod
    def _ssh_command_config(cls, ssh_id, config):
        """Return the git options that make ssh send keepalives and offer the
        key ssh_id names. Without an ssh ID, return none if the environment
        or config, a pygit2 Config, already names an ssh command.

        """
        if ssh_id:
            # git runs core.sshCommand through a shell.
            key = shlex.quote(str(Path.home() / ".ssh" / ssh_id))
            return ["-c", f"core.sshCommand=ssh -i {key} {cls._SSH_KEEPALIVE}"]
        if (
            "GIT_SSH_COMMAND" in os.environ
            # core.sshCommand would take precedence over it.
            or "GIT_SSH" in os.environ
            or "core.sshCommand" in config
            or cls._cli_config_names_ssh_command()
        ):
            return []
        return ["-c", f"core.sshCommand=ssh {cls._SSH_KEEPALIVE}"]

    @staticmethod
    def _cli_config_names_ssh_command():
        """Return whether a parent git's -c options name core.sshCommand."""
        # pygit2 does not read these, so git config alone would miss them.
        if (
            "core.sshcommand"
            in os.environ.get("GIT_CONFIG_PARAMETERS", "").lower()
        ):
            return True
        count = os.environ.get("GIT_CONFIG_COUNT", "")
        return count.isdigit() and any(
            os.environ.get(f"GIT_CONFIG_KEY_{i}", "").lower()
            == "core.sshcommand"
            for i in range(int(count))
        )

    def _git_cli_env(self):
        """Return the environment for a git CLI command, without the
        variables that name a repository.

        """
        env = dict(os.environ)
        # A command names its repository with --git-dir or its cwd. These
        # variables would still point it at another one. The list is git's
        # own from rev-parse --local-env-vars, less the -c config a parent
        # git passes.
        for name in self._REPOSITORY_ENV:
            env.pop(name, None)
        return env

    def _run_git_cli(self, command, timeout, cwd=None, capture_stderr=False):
        """Run the git CLI command, an argument list, and return the
        CompletedProcess. Raise OSError if git cannot run and
        subprocess.TimeoutExpired once git and ssh are stopped after
        timeout seconds.

        """
        # Fail rather than prompt for credentials. An empty GIT_ASKPASS
        # stops git from running an askpass program, and a new session has
        # no terminal for ssh to prompt on.
        env = self._git_cli_env()
        env.update(
            GIT_TERMINAL_PROMPT="0",
            GIT_ASKPASS="",
            SSH_ASKPASS_REQUIRE="never",
        )
        proc = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            # Only a caller that reports git's error needs it.
            stderr=subprocess.PIPE if capture_stderr else subprocess.DEVNULL,
            text=True,
            # A hook or the remote may write any bytes.
            errors="replace",
            start_new_session=True,
        )
        try:
            out, err = proc.communicate(timeout=timeout)
        except BaseException:
            # Stop ssh as well as git. The new session keeps Ctrl-C from
            # reaching them. TERM first lets git remove its temporary files.
            try:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=2)
            finally:
                # A second Ctrl-C during the wait must not leave them running.
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                # A child that left the group may still hold a pipe, so
                # don't read it to the end.
                proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()
                proc.wait()
            raise
        return subprocess.CompletedProcess(command, proc.returncode, out, err)

    def _run_transfer(self, command, failure, timeout, cwd=None):
        """Run the git CLI command for a clone or fetch and return the
        CompletedProcess. Raise GitProjectError, prefixed with failure, if
        git cannot run, fails or runs past timeout seconds.

        """
        try:
            result = self._run_git_cli(
                command, timeout, cwd=cwd, capture_stderr=True
            )
        except subprocess.TimeoutExpired:
            raise GitProjectError(
                f"{failure}: timed out after {timeout} seconds"
            ) from None
        except OSError:
            raise GitProjectError(f"{failure}: cannot run git") from None
        if result.returncode != 0:
            raise GitProjectError(f"{failure}: {self._error_detail(result)}")
        return result

    @staticmethod
    def _error_detail(result):
        """Return git's stderr in result as one printable line of bounded
        length, or the exit code if stderr is empty.

        """
        lines = (
            "".join(c for c in line if c.isprintable()).strip()
            for line in (result.stderr or "").splitlines()
        )
        detail = " ".join(line for line in lines if line)
        if len(detail) > 500:
            detail = detail[:497] + "..."
        if not detail:
            detail = f"git exited with code {result.returncode}"
        return detail

    def _run_remote_git(self, args):
        """Run the git CLI with args on this repository and return the
        CompletedProcess, or None if git could not run or timed out.

        """
        command = [
            "git",
            *self._ssh_command_config(self.get_ssh_id(), self._repo.config),
            "--git-dir",
            self._repo.path,
            *args,
        ]
        # --git-dir makes the cwd the top of the work tree, and a pre-push
        # hook runs there.
        cwd = self._repo.workdir or self._repo.path
        try:
            return self._run_git_cli(command, self.REMOTE_TIMEOUT, cwd=cwd)
        except (OSError, subprocess.TimeoutExpired):
            return None

    def run_git(self, args, cwd=None, attach=False, timeout=None):
        """Run the git CLI with args, an argument list, in cwd and return its
        exit status, or the negative signal number if a signal killed git.
        git finds its repository from cwd, which defaults to the top of this
        repository's work tree, or its git dir if bare. With attach, git
        uses the terminal for input and output and may prompt, and there is
        no time limit. Otherwise git's output is discarded, it fails rather
        than prompt, and it is stopped after timeout seconds, LOCAL_TIMEOUT
        by default. Ctrl-C
        raises KeyboardInterrupt: with attach once git exits, otherwise
        after stopping git. Raise ValueError if attach is given a timeout,
        and GitProjectError if git cannot run or times out, or if cwd is
        None and this Git has no repository.

        """
        if attach and timeout is not None:
            raise ValueError("run_git: attach takes no timeout")
        command = ["git", *args]
        if cwd is None:
            cwd = self._repo.workdir or self._repo.path
        if attach:
            # Keep our buffered output ahead of git's.
            sys.stdout.flush()
            sys.stderr.flush()
        try:
            if not attach:
                if timeout is None:
                    timeout = self.LOCAL_TIMEOUT
                return self._run_git_cli(command, timeout, cwd=cwd).returncode
            proc = subprocess.Popen(command, cwd=cwd, env=self._git_cli_env())
        except subprocess.TimeoutExpired:
            raise GitProjectError(
                f"git timed out after {timeout} seconds"
            ) from None
        except OSError:
            raise GitProjectError("cannot run git") from None
        try:
            return proc.wait()
        except KeyboardInterrupt:
            # Ctrl-C reached git too. Let it clean up before passing the
            # interrupt on.
            proc.wait()
            raise

    def remote_branch_exists(self, branch_name, remote):
        """Return whether the given branch exists on the given remote. Raise
        GitProjectError if the remote cannot be reached.

        """
        refname = self.branch_name_to_refname(branch_name)
        # FIXME: There is no way to get the branch's name on the remote side,
        # so assume it matches the local name.
        result = self._run_remote_git(
            ["ls-remote", "--exit-code", "--", remote, refname]
        )
        # ls-remote exits with 2 when no ref matches.
        if result is None or result.returncode not in (0, 2):
            raise GitProjectError(
                f"cannot reach remote {remote} to check {branch_name}"
            )
        # A pattern matches any ref that ends with it, so check the name.
        for line in result.stdout.splitlines():
            if line.partition("\t")[2] == refname:
                return True
        return False

    def get_remote_refnames(self, remote):
        """Return the refnames the given remote has, without HEAD. Raise
        GitProjectError if the remote cannot be reached.

        """
        result = self._run_remote_git(["ls-remote", "--refs", "--", remote])
        if result is None or result.returncode != 0:
            raise GitProjectError(f"cannot reach remote {remote}")
        return [line.partition("\t")[2] for line in result.stdout.splitlines()]

    def delete_remote_branch(self, branch_name, remote):
        """Remove the given local branch from the given remote. Raise
        GitProjectError if the remote cannot be reached or refuses.

        """
        # FIXME: What if the remote branch is not in refs/heads?
        refname = self.branch_name_to_refname(branch_name)
        result = self._run_remote_git(
            ["push", "--porcelain", "--delete", "--", remote, refname]
        )
        if result is not None and result.returncode == 0:
            return
        # Each porcelain ref line is flag, refspec and summary, separated by
        # tabs. The summary gives the reason, and the line holds no URL.
        reason = ""
        if result is not None:
            for line in result.stdout.splitlines():
                fields = line.split("\t")
                if len(fields) == 3 and fields[1] == f":{refname}":
                    # The remote may write the reason, so drop control
                    # characters.
                    reason = "".join(c for c in fields[2] if c.isprintable())
        if reason:
            raise GitProjectError(
                f"remote {remote} refused to delete {branch_name}: {reason}"
            )
        raise GitProjectError(
            f"cannot delete {branch_name} on remote {remote}"
        )

    def validate_config(self):
        """Ensure the git config is sane.  This is primarily a development debugging
        tool."""
        if not self.has_repo():
            return

        found = {}

        def report_error(lines, message):
            for line in lines:
                print(line.rstrip())
            raise Exception(message)

        confpath = Path(f"{self._repo.path}")
        # This might be a worktree.  Make sure we have a config file and if not,
        # walk up until se wee one.
        while not os.path.exists(confpath / "config"):
            newpath = confpath.parent
            if newpath == confpath:
                raise Exception(
                    f"Cannot find git config file in {self._repo.path}"
                )
            confpath = newpath

        with open(confpath / "config") as conffile:
            lines = []
            secpath = ""
            section = None
            for line in conffile:
                lines.append(line)
                # Match a section header.
                match = re.match(r'^\[([^\s]*)( "([^"]*)")?\]$', line.strip())
                if match:
                    prefix = match.group(1)
                    suffix = match.group(3)  # Could be None
                    secpath = f"{prefix}.{suffix}" if suffix else f"{prefix}"
                    if secpath not in found:
                        found[secpath] = set()
                    section = found[secpath]
                else:
                    # Not a section header, try to match key = value.
                    match = re.match(r"^\s*([^\s=]+) = (.+)$", line.strip())
                    if match:
                        matched_key = match.group(1)
                        matched_value = match.group(2)
                        item = f"{matched_key} = {matched_value}"
                        if section is None:
                            report_error(
                                lines, f"git config {item} not in section"
                            )

                        if item in section:
                            report_error(
                                lines,
                                f"git config duplicate entry {secpath}.{item}",
                            )
                        section.add(item)
